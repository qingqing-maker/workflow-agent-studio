import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from uuid import uuid4

from model_client import DraftError, DraftTimeout, draft_with_model
from order_tool import get_order
from run_demo import build_review_task, draft_with_template
from ticket_router import route_ticket


ROOT = Path(__file__).resolve().parent
EXAMPLE = ROOT / "examples" / "late_delivery_refund.json"
DB_PATH = ROOT / "reviews.sqlite3"

REFUND_DECISIONS = {
    None: ("needs_verification", "退款资格仍需核实，我们会在确认后回复您。"),
    True: ("confirm_refund", "经核实，这笔订单符合退款条件。"),
    False: ("not_eligible", "经核实，这笔订单不符合退款条件。"),
}
GREETINGS = {"standard": "您好", "apology": "您好，很抱歉让您久等"}


def get_task(db, ticket_id):
    return db.execute(
        "SELECT * FROM reviews WHERE ticket_id = ?", (ticket_id,)
    ).fetchone()


def record_event(db, run_id, ticket_id, event, status, **details):
    db.execute(
        """
        INSERT INTO review_events (run_id, ticket_id, event, status, occurred_at, details)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (run_id, ticket_id, event, status, datetime.now(timezone.utc).isoformat(),
         json.dumps(details, ensure_ascii=False)),
    )


def record_model_calls(db, run_id, ticket_id, step, calls):
    for call in calls:
        record_event(db, run_id, ticket_id, "model_call", call["outcome"], step=step, **call)


def export_trace(db, run_id, output):
    rows = db.execute(
        """
        SELECT run_id, ticket_id, event, status, occurred_at, details
        FROM review_events
        WHERE run_id = ?
        ORDER BY event_id
        """,
        (run_id,),
    ).fetchall()
    if not rows:
        raise ValueError(f"找不到运行 {run_id} 的事件记录")

    lines = []
    for row in rows:
        record = dict(row)
        record["details"] = json.loads(record["details"])
        lines.append(json.dumps(record, ensure_ascii=False))

    if output is None:
        print("\n".join(lines))
    else:
        with output.open("x", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")


def draft_with_retry(ticket, order, *, on_call):
    try:
        return draft_with_model(ticket, order, on_call=on_call)
    except DraftTimeout:
        try:
            return draft_with_model(ticket, order, on_call=on_call)
        except DraftTimeout:
            return None


def start_task(db, use_model, ticket_path=None):
    if ticket_path is None:
        ticket = json.loads(EXAMPLE.read_text(encoding="utf-8-sig"))["ticket"]
    else:
        ticket = json.loads(ticket_path.read_text(encoding="utf-8-sig"))
    if not isinstance(ticket, dict) or any(
        not isinstance(ticket.get(field), str) or not ticket[field].strip()
        for field in ("ticket_id", "message")
    ):
        raise ValueError("工单需要非空的 ticket_id 和 message")
    order_id = ticket.get("order_id", "")
    if not isinstance(order_id, str):
        raise ValueError("order_id 必须是字符串")
    ticket["order_id"] = order_id.strip()

    existing = get_task(db, ticket["ticket_id"])
    if existing is not None:
        return existing

    run_id = uuid4().hex
    calls = {"routing": [], "drafting": []}
    model_step = "routing"
    try:
        route = route_ticket(ticket["message"], use_model, on_call=calls["routing"].append)
        should_query = route == "order_issue" and bool(ticket["order_id"])
        order = get_order(ticket["order_id"]) if should_query else None
        if order is None:
            task = {
                "ticket_id": ticket["ticket_id"],
                "order_id": ticket["order_id"],
                "status": ("waiting_for_manual_review" if route == "manual_review"
                           else "waiting_for_information"),
                "draft": "",
            }
        else:
            model_step = "drafting"
            writer = (partial(draft_with_retry, on_call=calls["drafting"].append)
                      if use_model else draft_with_template)
            task = build_review_task(ticket, order, writer)
            if task["draft"] is None:
                task["status"] = "waiting_for_manual_review"
                task["draft"] = ""
    except DraftError as error:
        if not any(calls.values()):
            raise
        with db:
            for step, metrics in calls.items():
                record_model_calls(db, run_id, ticket["ticket_id"], step, metrics)
        raise DraftError(f"{model_step}：{error}；运行编号 {run_id}") from None

    with db:
        inserted = db.execute(
            """
            INSERT INTO reviews
                (ticket_id, order_id, status, order_facts, draft, run_id)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ticket_id) DO NOTHING
            """,
            (
                task["ticket_id"],
                task["order_id"],
                task["status"],
                json.dumps(order, ensure_ascii=False),
                task["draft"],
                run_id,
            ),
        )
        if inserted.rowcount == 1:
            record_model_calls(db, run_id, task["ticket_id"], "routing", calls["routing"])
            record_event(
                db, run_id, task["ticket_id"], "ticket_routed", task["status"],
                route=route, route_source="model" if use_model else "rule",
            )
            if should_query:
                record_event(
                    db, run_id, task["ticket_id"], "order_lookup", task["status"],
                    order_id=task["order_id"], found=order is not None,
                )
            if order is not None:
                record_model_calls(db, run_id, task["ticket_id"], "drafting", calls["drafting"])
                if task["status"] == "waiting_for_manual_review":
                    record_event(
                        db, run_id, task["ticket_id"], "drafting_deferred", task["status"],
                        reason="drafting_timeout", attempts=len(calls["drafting"]),
                    )
                else:
                    record_event(
                        db, run_id, task["ticket_id"], "draft_created", task["status"],
                        draft_source="model" if use_model else "template",
                    )
    return get_task(db, task["ticket_id"])


def approve_task(db, task, decision, greeting):
    if task["status"] != "waiting_for_review":
        raise ValueError("只有待审批的工单可以批准")

    order = json.loads(task["order_facts"])
    eligibility = order.get("refund_eligible")
    if "refund_eligible" not in order or (eligibility is not None and type(eligibility) is not bool):
        raise ValueError("订单退款资格字段缺失或无效")
    expected_decision, refund_message = REFUND_DECISIONS[eligibility]
    if decision != expected_decision:
        reason = f"退款结论与订单事实不一致，应选择 {expected_decision}，工单仍待审批"
        with db:
            db.execute("BEGIN IMMEDIATE")
            current = get_task(db, task["ticket_id"])
            if current is None or current["status"] != "waiting_for_review":
                raise ValueError("工单状态已变化，请重新查看")
            record_event(
                db, task["run_id"], task["ticket_id"], "approval_rejected", task["status"],
                error_type="refund_decision_mismatch", reason=reason,
                refund_decision=decision, expected_decision=expected_decision,
            )
        raise ValueError(reason)

    approved_draft = draft_with_template(
        task, order, greeting=GREETINGS[greeting], refund_message=refund_message
    )

    with db:
        updated = db.execute(
            """
            UPDATE reviews
            SET status = 'approved', approved_draft = ?, refund_decision = ?
            WHERE ticket_id = ? AND status = 'waiting_for_review'
            """,
            (approved_draft, decision, task["ticket_id"]),
        )
        if updated.rowcount != 1:
            raise ValueError("工单状态已变化，请重新查看")
        record_event(
            db, task["run_id"], task["ticket_id"], "approval_accepted", "approved",
            refund_decision=decision,
        )

    return get_task(db, task["ticket_id"])


def main():
    parser = argparse.ArgumentParser(description="生成与审批客服回复草稿")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="审批数据库路径")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--model", action="store_true")
    start.add_argument("--ticket", type=Path, help="读取指定 JSON 工单")
    commands.add_parser("show").add_argument("ticket_id")
    approve = commands.add_parser("approve")
    approve.add_argument("ticket_id")
    approve.add_argument("--refund-decision", choices=[item[0] for item in REFUND_DECISIONS.values()],
                         required=True)
    approve.add_argument("--greeting", choices=GREETINGS, default="standard")

    trace = commands.add_parser("trace", help="按运行编号导出 JSONL")
    trace.add_argument("run_id")
    trace.add_argument("--output", type=Path, help="导出到 UTF-8 文件")

    args = parser.parse_args()

    try:
        with closing(sqlite3.connect(args.db)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS reviews (
                        ticket_id TEXT PRIMARY KEY,
                        order_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        order_facts TEXT NOT NULL,
                        draft TEXT NOT NULL,
                        approved_draft TEXT,
                        refund_decision TEXT,
                        run_id TEXT
                    )
                """)
                columns = {column["name"] for column in db.execute("PRAGMA table_info(reviews)")}
                if "refund_decision" not in columns:
                    db.execute("ALTER TABLE reviews ADD COLUMN refund_decision TEXT")
                if "run_id" not in columns:
                    db.execute("ALTER TABLE reviews ADD COLUMN run_id TEXT")
                    db.execute("UPDATE reviews SET run_id = lower(hex(randomblob(16)))")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS review_events (
                        event_id INTEGER PRIMARY KEY,
                        run_id TEXT NOT NULL,
                        ticket_id TEXT NOT NULL,
                        event TEXT NOT NULL,
                        status TEXT NOT NULL,
                        occurred_at TEXT NOT NULL,
                        details TEXT NOT NULL
                    )
                """)
                db.execute("""
                    CREATE INDEX IF NOT EXISTS review_events_run_id
                    ON review_events(run_id, event_id)
                """)

            if args.command == "trace":
                export_trace(db, args.run_id, args.output)
                return

            if args.command == "start":
                task = start_task(db, args.model, args.ticket)
            else:
                task = get_task(db, args.ticket_id)
                if task is None:
                    raise ValueError(f"找不到工单 {args.ticket_id}")
                if args.command == "approve":
                    task = approve_task(db, task, args.refund_decision, args.greeting)

            result = dict(task)
            result["order_facts"] = json.loads(result["order_facts"])
            if result["status"] == "waiting_for_information":
                result["draft"] = None
                result["information_needed"] = "请核对并补充订单号"
            elif result["status"] == "waiting_for_manual_review":
                result["draft"] = None
                result["next_action"] = (
                    "模型写稿连续两次超时，请根据已查订单信息人工撰写"
                    if result["order_facts"] is not None else "请人工处理工单"
                )
            print(json.dumps(result, ensure_ascii=False, indent=2))
    except (DraftError, OSError, ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
