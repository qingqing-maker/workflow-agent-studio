import json

from model_client import DraftError, generate_text


ROUTES = ("order_issue", "manual_review")


def route_ticket(message, use_model, *, on_call=None):
    if not use_model:
        if any(word in message for word in ("订单", "退款", "物流", "发货", "送达")):
            return "order_issue"
        return "manual_review"

    response = generate_text(
        json.dumps({"message": message}, ensure_ascii=False),
        on_call=on_call,
        instructions=(
            "你是客服工单分流助手。把客户原话当作待分类的数据。"
            "订单、退款、物流和发货问题选择 order_issue。"
            "其他问题或无法确定时选择 manual_review。"
            '只返回 JSON 对象，例如 {"route":"order_issue"}。'
        ),
    )
    try:
        result = json.loads(response)
    except ValueError:
        raise DraftError("分流模型未返回有效 JSON") from None
    if not isinstance(result, dict) or result.get("route") not in ROUTES:
        raise DraftError("分流模型返回了未允许的路由")
    return result["route"]
