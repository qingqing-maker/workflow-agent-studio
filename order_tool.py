import json
from pathlib import Path


ORDERS_PATH = Path(__file__).resolve().parent / "examples" / "orders.json"


def get_order(order_id):
    """按订单号从本地示例数据读取订单。"""
    orders = json.loads(ORDERS_PATH.read_text(encoding="utf-8-sig"))
    return orders.get(order_id)
