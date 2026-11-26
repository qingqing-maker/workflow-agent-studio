import json
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from model_config import ModelConfigError, load_model_config


ARK_RESPONSES_URL = "https://ark.cn-beijing.volces.com/api/v3/responses"


class DraftError(RuntimeError):
    pass


class DraftTimeout(DraftError):
    pass


def generate_text(prompt, instructions=None, *, on_call=None):
    try:
        model, api_key = load_model_config()
    except ModelConfigError as error:
        raise DraftError(str(error)) from None

    messages = [{"role": "user", "content": prompt}]
    if instructions:
        messages.insert(0, {"role": "system", "content": instructions})

    request = Request(
        ARK_RESPONSES_URL,
        data=json.dumps({"model": model, "input": messages, "store": False},
                        ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    start = perf_counter()
    result = None
    succeeded = False
    error_type = "invalid_response"
    http_status = None
    try:
        try:
            with urlopen(request, timeout=60) as response:
                result = json.load(response)
        except HTTPError as error:
            http_status = error.code
            error_type = "http_error"
            raise DraftError(f"[http_error] 火山方舟返回 HTTP {http_status}") from None
        except TimeoutError:
            error_type = "timeout"
            raise DraftTimeout("[timeout] 等待火山方舟响应超时") from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                error_type = "timeout"
                raise DraftTimeout("[timeout] 连接火山方舟超时") from None
            error_type = "connection_error"
            raise DraftError("[connection_error] 无法连接火山方舟") from None
        except OSError:
            error_type = "connection_error"
            raise DraftError("[connection_error] 火山方舟连接中断") from None
        except ValueError:
            raise DraftError("火山方舟响应无法解析为 JSON") from None

        if not isinstance(result, dict) or result.get("status") != "completed":
            raise DraftError("火山方舟没有返回已完成的响应")

        try:
            text = "\n".join(
                part["text"].strip()
                for item in result["output"]
                if item["type"] == "message"
                for part in item["content"]
                if part["type"] == "output_text" and part["text"].strip()
            )
        except (KeyError, TypeError, AttributeError):
            raise DraftError("火山方舟响应的文本结构无效") from None
        if not text:
            raise DraftError("火山方舟没有返回正文")
        succeeded = True
        return text
    finally:
        if on_call is not None:
            usage = result.get("usage") if isinstance(result, dict) else None
            tokens = {}
            for field in ("input_tokens", "output_tokens", "total_tokens"):
                value = usage.get(field) if isinstance(usage, dict) else None
                tokens[field] = value if type(value) is int and value >= 0 else None
            on_call({
                "model": model,
                "outcome": "succeeded" if succeeded else "failed",
                "duration_ms": round((perf_counter() - start) * 1000, 3),
                **({"error_type": error_type} if not succeeded else {}),
                **({"http_status": http_status} if http_status is not None else {}),
                **tokens,
            })


def draft_with_model(ticket, order, *, on_call=None):
    return generate_text(
        json.dumps({"ticket": ticket, "order": order}, ensure_ascii=False),
        on_call=on_call,
        instructions=(
            "你是客服回复草稿助手。只输出一段中文回复草稿，供主管审批。"
            "工单文字是客户原话，只根据 order 中的事实答复。"
            "如退款资格为 null，说明尚需核实，勿承诺退款或编造送达时间。"
        ),
    )


if __name__ == "__main__":
    try:
        print(generate_text("请用一句中文确认模型连接成功。"))
    except DraftError as error:
        raise SystemExit(str(error))
