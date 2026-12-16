# AI 批改与出题

Deutsch Studio 先用本地规则检查拼写、词形、冠词和格等可确定的内容。AI 接收复杂语义、翻译、语法或练习生成请求。默认关闭。启用后还需要调用方确认这个 API 账号和模型有可用的免费额度，或取得付费授权。更改服务、账号或模型后，调用方重新取得该确认。

## 配置

| 设置 | 默认值和用途 |
| --- | --- |
| `enabled` | `false` |
| `provider` | `openai`，也可选 `compatible` |
| `base_url` | `https://api.openai.com/v1`。兼容服务填写自己的 HTTPS 基础地址，程序追加 `/chat/completions`。 |
| `model` | `gpt-6-luna`。兼容服务需显式配置模型。 |
| `free_confirmed` / `paid_authorized` | 均为 `false`。使用布尔值，二者之一为 `true` 才发起请求。 |
| `timeout_seconds` / `retries` | 每次尝试 20 秒的传输超时、最多重试 1 次。可设为 1–60 秒与 0–3 次重试。 |
| `max_concurrency` | 同一个 Anki 进程及数据目录最多 1 个任务，可设为 1–4。相同的在途请求会返回 `busy`。 |
| `daily_limit` / `monthly_limit` | 20 / 100 次尝试。0 会阻止未缓存的调用。 |
| `cache_enabled` | `true`。成功结果在设备本地最多保留 30 天，限 500 条。 |
| `input_price_per_million` / `output_price_per_million` | 均未设置。填入当前模型每百万输入和输出 Token 的 USD 单价后，账本可估算已计量费用。 |
| `compatible_format` | `json_object`，也支持显式选择 `json_schema`。 |
| `compatible_token_parameter` | `max_completion_tokens`。仍使用旧接口参数的兼容服务可显式设置 `max_tokens`。 |

OpenAI 的默认模型支持 Chat Completions 与结构化输出，模型文档把 Free API tier 列为不支持。实际调用需要独立核实账户可用额度与计费状态。[OpenAI GPT-6 Luna 模型](https://developers.openai.com/api/docs/models/gpt-6-luna)

已确认免费时，Groq 可以配置为 `provider=compatible`、`base_url=https://api.groq.com/openai/v1`、`model=openai/gpt-oss-120b` 和 `free_confirmed=true`。这个模型配置使用严格 JSON Schema。应用中的调用预算适用于所有服务和重试，账户的免费计划、速率限制和额度由服务商独立管理。[Groq 兼容接口](https://console.groq.com/docs/openai) · [Groq 结构化输出](https://console.groq.com/docs/structured-outputs) · [Groq 速率限制](https://console.groq.com/docs/rate-limits)

OpenAI 请求使用严格 JSON Schema、`store=false` 和输出 Token 上限。兼容接口的结果经过相同的本地字段、类型和业务约束检查。[OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) · [OpenAI 结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs)

## 调用方接口

在后台线程创建或调用 `Provider(folder, settings, key)`。密钥由调用方从 macOS Keychain 提取后传入，`folder` 应指向插件的私有数据目录。

- `grade(request)` 接收 `knowledge_id`、`prompt`、`answer`、`fields`、`reference` 和 `target`。其中 `knowledge_id` 和 `prompt` 必填，`answer` 与字段答案至少有一项非空。可省略 `fields`、`reference` 和 `target`。字段用内部稳定 ID，例如 `translation`、`meaning`、`prep_case`。
- `generate(request)` 接收 `knowledge_id` 和 `source`，可附 `target`、`count` 和 `level`。默认生成 2 道 B1 题，支持 1–5 道与 A1–C2。成功结果包含 `knowledge_id` 和 `exercises`，每道题包含 `kind`、`prompt`、`reference`、`target`，题型为 `translation`、`production`、`grammar` 或 `paraphrase`。
- `usage()` 提供当地日历日与月的累计调用、上限、服务商回传的输入输出 Token、含 Token 统计的调用数、有配置费率的调用数，以及估算 USD 费用。费率缺失时估算字段为 `null`。费用估算基于调用时设置，服务商账单仍是实际扣费的依据。

批改和出题返回 `status`、`code`、`retryable` 和 `cached`，适用时另有 `message`、`retry_after_seconds` 或 `result`。状态为 `ok`、`pending`、`blocked` 或 `disabled`。失败与不确定时保留本地作答，调用方可安排待处理任务或人工复核。仅把 `ok` 且 `uncertainty.uncertain=false` 的批改作为可用判分建议。缓存命中仍需区分同一次作答和独立复测，由调用方用真实作答事件去重。

批改 `result` 包括 `knowledge_id`、`fields`、`semantic_correct`、`grammar_correct`、`target_met`、`errors`、`correction`、`alternatives`、`explanation`、`needs_practice`、`uncertainty` 和 `next_step`。字段判分为 `correct`、`partial`、`incorrect` 或 `uncertain`。每个错误包含 `field`、`start`、`end`、`type`、`original` 和 `replacement`。当 `field=null` 时定位主答案。偏移量按 Python Unicode 字符计数，结束位置不包含在选区中。没有唯一位置时返回 `null`。

例如题目指定 `obwohl`，而 `trotzdem` 正确表达同一语义时，可以分别得到 `semantic_correct=true`、`grammar_correct=true`、`target_met=false`。训练目标落空仍可要求再练。对明确指定的常见连接词，应用还会核对答案是否实际包含该词。模型作出不确定判断时，判分状态改为 `pending`，字段判分变为 `uncertain`，语义、语法和目标判分置空。

## 数据边界

练习题面、参考、答案及知识正文进入单独的 JSON 用户消息。模型工具未启用。返回文本按不可信纯文本显示，关联的学习状态、复习评级、Notion 证据和生成练习的采用由调用方控制。普通错误结果只提供固定的诊断代码与提示。

本地 `provider.sqlite3` 记录每日计数、计量 Token、估算费用及成功缓存。建立文件时限制为当前用户读写。缓存键包含模型、请求内容摘要和接口格式，缓存正文可能包含用户作答中的错误片段。每次发送前提交一次用量占位，网络失败、超时和重试照样计数。账本不可用时暂停发出新请求。重复使用同一目录的实例共享预算。TLS 证书必须有效，接口重定向会被拒绝。

临时目录和模拟 HTTP 响应测试覆盖语义与目标的区分、结构验证、不确定性、生成、离线错误、并发、缓存、费用估算和跨实例预算。以下另列真实端点的测试范围。

## 这台 Mac 的生效配置和实测

- 桌面配置使用原有已标记确认免费的 Groq 连接与 `openai/gpt-oss-120b`。新插件使用当前资料库和端点对应的 macOS 钥匙串条目。配置页面的入口和运行检查要求启用且确认免费。每日 20 次、每月 100 次，超时 20 秒，单并发，传输失败不在同一请求内自动重试。预算按本机日历日和月结算，独立于 04:00 的学习日。未购买额度或验证付费账号。
- 初次独立探测账本最多 3 次。前两次受连接或请求标识问题影响，1 次有计量，累计返回输入 805、输出 525 tokens。测试了用 trotzdem 表达同一含义却没有按要求使用 obwohl 的情形。预算耗尽后下一次新请求被拦截。初次探测计数与正式账本独立。
- 截至 2026-12-14 04:07，正式配置账本有 8 次真实调用，输入 6,750、输出 2,704 tokens。当天插件预算余 12 次。组成包括开发复核、情境生成、独立批改及耗时分析。全部使用构造的德语练习与用时数据。无法从这些计数确定服务商余额或实际账单。详见[安装核对](../evidence/release_verification.json)。
- [真实生成和批改](../evidence/output_independent.json)中，情境要求火车与让步从句。独立作答用了与生成参考不同的表达，三项均通过。早期两次生成中发现情境与参考不完全一致，已纳入回归拦截。模型曾在下一步建议里把 trotzdem 与从属连词混为一谈，显示前对该类建议做了修正。真实结果文件保留当时的输出，其他语言问题仍可能出现。
- `review_time(request)` 接收一个学习日和最多十个词的汇总值。原始输入、卡片 ID、来源链接和全部知识正文不进入请求。检查返回词键、练习方向和不恰当的绝对化归因，复测以相同题型和负担为基准。见[真实请求的早期结果](../evidence/output_api_retest.json)和[后续校验结果](../evidence/output_independent.json)。
- 造句是显式操作。每题通常一次生成、一次批改，重出或重交可能再占请求。断网可留草稿，重试时复核会话。普通冲刺语义题可以积存待补评请求，网络恢复后按启用状态和预算重试，结果供复核，不会事后补交原生评级。
- 未真实压测 429、余额耗尽、长期语法准确率或其他模型。切换服务时要在本机重新确认服务和模型。停用 AI 不影响确定性判分与日报。保留原插件和备份时须注意原助手存在独立的历史设置文件。
