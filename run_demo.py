import argparse
import json
from pathlib import Path

from model_client import DraftError, draft_with_model


def draft_with_template(ticket, order, *, greeting="您好", refund_message=None):
    draft_parts = [
        f'{greeting}，您的订单 {order["order_id"]} 当前状态为{order["shipping_status"]}。'
    ]
    if order["delivery_window_missed"]:
        draft_parts.append("订单已超过预计送达时间。")
    if refund_message is not None:
        draft_parts.append(refund_message)
    elif order["refund_eligible"] is None:
        draft_parts.append("退款资格仍需核实，我们会在确认后回复您。")

    return "".join(draft_parts)


def build_review_task(ticket, order, draft_writer=draft_with_template):
    if ticket["order_id"] != order["order_id"]:
        raise ValueError("查询结果中的订单号与工单不一致")

    return {
        "ticket_id": ticket["ticket_id"],
        "order_id": order["order_id"],
        "status": "waiting_for_review",
        "draft": draft_writer(ticket, order),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成待审批的客服草稿")
    parser.add_argument("--model", action="store_true", help="使用模型生成草稿")
    args = parser.parse_args()

    example_path = (
        Path(__file__).parent / "examples" / "late_delivery_refund.json"
    )
    example = json.loads(example_path.read_text(encoding="utf-8-sig"))
    draft_writer = draft_with_model if args.model else draft_with_template
    try:
        result = build_review_task(example["ticket"], example["order"], draft_writer)
    except (DraftError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
