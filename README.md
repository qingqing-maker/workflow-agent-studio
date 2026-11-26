# Workflow Agent Studio

面向中小团队的业务流程自动化工作台。当前版本提供一个命令行示例，用于验证客服工单如何从订单事实生成回复草稿，并进入待审批状态。

## 演示场景

客户反馈订单 `A101` 已超过预计送达时间，询问能否退款。样例中的订单仍在运输中，退款资格未知。程序核对订单号，根据订单事实生成草稿，并将工单 `T001` 标记为 `waiting_for_review`。

默认演示使用本地 JSON 和固定回复模板。脚本输出待审批状态与草稿，供主管检查。

## 运行

需要 Python 3，使用标准库。在项目根目录执行下面的命令。

```powershell
python run_demo.py
```

## 使用火山方舟生成草稿

模型调用集中在 `model_client.py`，通过火山方舟 Responses API 发送请求。配置完成后，可以单独测试连接，再用同一个模型客户端生成工单草稿。

在项目根目录运行一次配置脚本。默认模型为本项目已实测的 `kimi-k3-1-pro-261024`。

```powershell
python .\model_config.py setup
```

按提示输入 API Key。密钥使用 Windows DPAPI 加密后保存在当前用户的 `%LOCALAPPDATA%\WorkflowAgentStudio\ark-key.dpapi`。以后打开新终端或重启电脑，两个项目会自动读取这份配置。更换密钥时重新运行 `setup`。

```powershell
python .\model_config.py status
python .\model_client.py
python .\run_demo.py --model
```

`status` 仅检查本机配置。后两条分别验证方舟请求和工单草稿。已设置的 `ARK_API_KEY` 或 `ARK_MODEL` 可临时覆盖对应的本机配置。

[火山方舟 Responses API 文档](https://console.volcengine.com/ark/region:cn-beijing/docs/create-model-responses-api)

## 固定模板的预期结果

```json
{
  "ticket_id": "T001",
  "order_id": "A101",
  "status": "waiting_for_review",
  "draft": "您好，您的订单 A101 当前状态为运输中。订单已超过预计送达时间。退款资格仍需核实，我们会在确认后回复您。"
}
```

验收时检查两点。`status` 为 `waiting_for_review`，草稿明确说明退款资格仍需核实。

## 审批时校验退款结论

用独立的 SQLite 数据库重跑样例。在项目根目录运行：

```powershell
python review_workflow.py --db step4-demo.sqlite3 start
python review_workflow.py --db step4-demo.sqlite3 approve T001 --refund-decision confirm_refund
python review_workflow.py --db step4-demo.sqlite3 approve T001 --refund-decision needs_verification --greeting apology
python review_workflow.py --db step4-demo.sqlite3 show T001
```

示例订单的退款资格为 `null`。第二条命令应报错，工单仍待审批。第三条使用与订单事实一致的结论，以及主管选择的问候语，生成批准稿。最后一条应显示 `approved`、`refund_decision: needs_verification`、原稿和批准稿。

审批支持三种结论，分别对应退款资格未知、符合条件和不符合条件。按订单事实选择 `needs_verification`、`confirm_refund` 或 `not_eligible`。使用原数据库时，历史批准记录中的 `refund_decision` 为 `null`，表示该记录在引入结论校验之前保存。


## 导出审批运行记录

每次新建工单生成一个运行编号 `run_id`。退出后继续审批时，订单查询、草稿生成、审批拒绝和审批通过的事件使用同一编号。历史工单可以获得运行编号，事件从启用追踪后开始记录。

在 PowerShell 中用一个未使用的数据库路径复现：

```powershell
$db = Join-Path ([IO.Path]::GetTempPath()) ("workflow-" + [guid]::NewGuid().ToString("N") + ".sqlite3")
$task = python review_workflow.py --db $db start | ConvertFrom-Json
python review_workflow.py --db $db approve T001 --refund-decision confirm_refund
python review_workflow.py --db $db approve T001 --refund-decision needs_verification
python review_workflow.py --db $db trace $task.run_id
```

第一次审批预期返回退出码 `1`，仍然会保存拒绝事件。导出结果每行一个 JSON 对象，按事件写入顺序排列。加上 `--output 路径` 可写入一个新的 UTF-8 文件。仓库中的 [审批追踪样例](examples/refund_review_trace.jsonl) 来自模板模式。

## 订单查询与待补资料

`start` 按工单的 `order_id` 调用只读工具 `get_order()`。工具从本地模拟订单表读取数据。查到订单后生成待审批草稿。查不到订单时，工单进入 `waiting_for_information`，返回核对订单号的提示，`draft` 为 `null`。

用一个新数据库运行两条路径：

```powershell
$db = Join-Path ([IO.Path]::GetTempPath()) ("workflow-step7-" + [guid]::NewGuid().ToString("N") + ".sqlite3")
python review_workflow.py --db $db start
$missing = python review_workflow.py --db $db start --ticket .\examples\missing_order_ticket.json | ConvertFrom-Json
$missing
python review_workflow.py --db $db trace $missing.run_id
```

分流后，`T001` 的订单 `A101` 可查到，会记录 `order_lookup` 和 `draft_created`。工单 `T002` 的订单 `A999` 查不到，`order_lookup` 的 `found` 为 `false`，流程进入待补资料。

## 工单分流

`start` 先判断工单类型。`order_issue` 进入订单流程，`manual_review` 进入 `waiting_for_manual_review`。工单带 `--model` 时，用方舟做分流；订单查到后，再用方舟生成草稿。默认演示用关键词规则做分流，用模板生成草稿。

```powershell
$db = Join-Path ([IO.Path]::GetTempPath()) ("workflow-step8-" + [guid]::NewGuid().ToString("N") + ".sqlite3")
python review_workflow.py --db $db start
$missing = python review_workflow.py --db $db start --ticket .\examples\missing_order_ticket.json | ConvertFrom-Json
$missing
python review_workflow.py --db $db trace $missing.run_id
$manual = python review_workflow.py --db $db start --ticket .\examples\business_hours_ticket.json | ConvertFrom-Json
$manual
python review_workflow.py --db $db trace $manual.run_id
```

营业时间工单只产生 `ticket_routed`。订单工单先产生 `ticket_routed`，随后按是否提供订单号、是否查到订单决定后续步骤。分流模型只能选择允许的两条路由，运行时会校验返回值。

### 验收真实模型分流

用 `start --model` 运行订单延误和客服营业时间样例，再用 `trace RUN_ID --output 路径` 导出两份记录。在独立的 `agent-observability-eval` 项目里，分别用 `order-routing` 和 `manual-review` 场景检查，并加上 `--require-model` 核对来源。

## 写稿超时后的处理

订单分流和查询完成后，如果写稿模型超时，程序用相同的订单事实再尝试写稿一次。恢复成功时生成待审批草稿。第二次仍超时时，工单进入 `waiting_for_manual_review`，保留订单事实供人工撰写，并记录 `drafting_deferred`。追踪保留两次写稿调用的耗时和结果。

## 模型调用耗时与 Token

每次模型请求产生一条 `model_call` 事件。事件的 `details` 包含模型名称、步骤 `routing` 或 `drafting`、调用结果、`duration_ms`、`input_tokens`、`output_tokens` 和 `total_tokens`。方舟未提供的用量字段显示为 `null`。

完成一次性方舟配置后，从项目根目录运行以下命令，获得包含耗时和用量的两份新追踪文件。

```powershell
$prefix = Join-Path ([IO.Path]::GetTempPath()) ("workflow-step10-" + [guid]::NewGuid().ToString("N"))
$db = "$prefix.sqlite3"
$order = python .\review_workflow.py --db $db start --model | ConvertFrom-Json
python .\review_workflow.py --db $db trace $order.run_id --output "$prefix-order.jsonl"
$manual = python .\review_workflow.py --db $db start --model --ticket .\examples\business_hours_ticket.json | ConvertFrom-Json
python .\review_workflow.py --db $db trace $manual.run_id --output "$prefix-manual.jsonl"
Set-Location "..\agent-observability-eval"
python .\evaluate_trace.py "$prefix-order.jsonl" --scenario order-routing --require-model
python .\evaluate_trace.py "$prefix-manual.jsonl" --scenario manual-review --require-model
```

订单样例应显示两次模型调用，客服营业时间样例应显示一次。已保存的历史运行使用当时记录的字段。

## 项目文件

- [`run_demo.py`](run_demo.py) 读取样例、核对订单号、生成待审批的回复草稿。
- [`model_client.py`](model_client.py) 集中处理火山方舟 Responses API 调用，也可单独运行测试。
- [`examples/late_delivery_refund.json`](examples/late_delivery_refund.json) 提供模拟工单和订单事实。

## 后续计划

用导出的运行记录接入独立的评测平台。


## 回归测试

在当前仓库根目录运行以下命令。测试使用 Python 标准库和本地样例。

```powershell
python -B -m unittest discover -s tests -v
```

推送或提交拉取请求时，GitHub Actions 会用 Python 3.12 在 Windows 和 Ubuntu 上运行这些检查。模型调用在测试中用模拟响应，CI 无需配置方舟密钥。
