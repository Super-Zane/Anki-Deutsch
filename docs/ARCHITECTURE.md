# Deutsch Studio 架构与数据归属

本机版本 1.1.0，目标为 macOS 上的 Anki 26.11。用户入口与上线状态见 [README](README.md)，所有下文的远端操作均受独立授权开关约束。当前已导入知识，Notion 持续读写关闭。

## 一次学习经过哪些模块

| 模块 | 输入、职责与边界 |
| --- | --- |
| [app.py](deutsch_studio/app.py) | 注册资料库打开、关闭、同步后、撤销、原生正反面与评级回调，以及工具菜单和顶部入口。每个资料库拥有自己的运行对象。 |
| [ui.py](deutsch_studio/ui.py)、[settings_ui.py](deutsch_studio/settings_ui.py) | Qt 训练窗口、自动聚焦、字段反馈、题型切换、汇总、暂停恢复、诊断和紧急停用。使用系统明暗色板。 |
| [anki_adapter.py](deutsch_studio/anki_adapter.py) | 识别 A2、B1、托管知识卡，读取原生队首和 Deckline 计划。正式评级通过 Anki 调度器提交和核验。 |
| [fields.py](deutsch_studio/fields.py)、[engine.py](deutsch_studio/engine.py) | 将原有语法数据拆成带义项的任务，以独立键记录字段证据，控制显示、抽查、错题间隔和专项队列。无 Anki 写入。 |
| [audio.py](deutsch_studio/audio.py) | 优先核对并播放本地文件，必要时使用 macOS 德语语音，进程异步退出后再确认播放状态。 |
| [separation.py](deutsch_studio/separation.py) | 只在桌面复习渲染时移走旧版造句与翻译出题区域，保留词形输入、固定搭配、例句和原生按钮。在内存中暂停旧助手题池、预取和每日出题入口，关闭资料库或紧急停用时归还。 |
| [timing.py](deutsch_studio/timing.py)、[time_ui.py](deutsch_studio/time_ui.py)、[reports.py](deutsch_studio/reports.py) | 前台正面计时、原生 WebView 上方的透明鼠标事件标签、日报、可比用时、抽考、按需 AI 和日终证据。词形样本在 [b1_counts.json](deutsch_studio/b1_counts.json)。 |
| [output.py](deutsch_studio/output.py)、[output_tasks.py](deutsch_studio/output_tasks.py)、[output_ui.py](deutsch_studio/output_ui.py) | 已学词筛选、B1 结构、情境生成、独立批改、草稿、结果与撤销。与背词的时间、字段进度和正式评级分离。 |
| [knowledge.py](deutsch_studio/knowledge.py) | 生成精简训练项，匹配原笔记，预览、批量写入及回读。所有知识页面内容先当作普通文本处理。 |
| [bridge.py](deutsch_studio/bridge.py)、[notion.py](deutsch_studio/notion.py) | 校验指定数据源、增量读取、检查原页、回执、异常退避、冲突与单向日期镜像。[接口约定](docs/NOTION_API.md) |
| [provider.py](deutsch_studio/provider.py)、[vault.py](deutsch_studio/vault.py) | 账户和端点分开取钥匙串凭据，发送最小必要数据，核验结构和业务规则，维护本机用量及缓存。[接口与用量](docs/PROVIDER.md) |
| [state.py](deutsch_studio/state.py) | 版本迁移、短连接事务、会话、证据、映射、冲突和待发送队列。 |

## 写入边界

1. **Anki 管笔记和复习。** 读取用 Anki 的 Collection、调度器和只读查询。正式新增、更新、评级只走提供的 API。原生界面由 Anki 自行判级，插件仅观察。冲刺、耗时词抽考、造句均不会向原生调度器提交。
2. **FSRS 管长期日期。** 只有仍存在单一卡、单一版本映射、有效原生记录和记忆状态，且位于常规复习队列，才允许构造日期镜像。同步目标是复习卡的「下次复习」。普通冲刺和造句无法生成镜像。插件不使用 Notion 的日期调整排程。
3. **Deckline 管配额。** 按已安装 3.2.0 的函数计算目标。调用在独立的函数命名空间里执行，仅使用插件自己的只读计数路径，拦截配置保存。原 Deckline 模块不变。接口缺失时报告未连接，停下依赖配额的新卡流程。日期可在 Deckline 中修改，Studio 中的日期为降级预设。
4. **Notion 管内容。** 旧词卡以自己的字段为准。匹配的内容仅关联。新建知识卡放在 `Deutsch Studio · 德语知识`，使用单独笔记类型 `Deutsch Studio · 主动回忆`。本地或来源修改出现冲突时保留两端，进入核查。无自动删除。
5. **插件管训练。** 本地证据比远端摘要详细。AI 只返回数据，对外不可操作 Anki、Notion、文件或工具。授权回传与授权读入独立。所有自动同步都依赖 Anki 运行。

## 本地状态与恢复

同一台 Mac 不同 Anki 资料库按绝对路径的 SHA-256 摘要前 20 位分目录，位于插件 `user_files/` 下。移动或重命名资料库会改变目录和凭据标识，事先备份并核对映射。数据只在本机，对应明文文件受用户权限保护。完整备份另行加密。

| 文件或表 | 保存内容 |
| --- | --- |
| `training.sqlite3` 的 `kv` | 本机设置、普通冲刺与耗时抽考的运行及暂存槽、独立输出会话、题池、草稿、撤销快照、来源规则、同步水位和预览。 |
| `fields`、`attempts` | 字段状态与每次冲刺的结果、此前状态、耗时和撤销标记。 |
| `native` | 正式评级唯一标记、预留、原生记录号、判分和变更前后状态。 |
| `mappings`、`issues` | 知识 ID、笔记 ID、GUID、内容版本、关联状态、需复核问题。 |
| `word_time`、`time_dirty` | 一次答题在单个学习日的时间切片和待重建日报版本。 |
| `output_attempts` | 造句题、原句、反馈、辅助与撤销状态。 |
| `outbox` | 独立的 `ai`、`notion`、`mirror` 通道，保存事件、下次可重试时间、状态和回执。 |
| `provider.sqlite3` | 本机请求计数、用量、模型返回缓存。 |
| `time_reports/` | 按学习日自动写入 Markdown、JSON。独立临时文件落盘再替换，脏标记在两份文件成功且版本仍一致时才清除。 |

1.1.0 在单笔事务内由 v2 添加 v3 计时表和 v4 输出记录表。高于当前支持版本时拒绝打开。本机已完成升级，旧七张表逐行摘要一致。还原见[恢复说明](docs/RECOVERY.md)。

## 异步任务和失败处理

- 原生查询和更改按 Anki 的 `QueryOp` 与 `CollectionOp` 队列执行。网络放在无 Collection 的工作线程。切换资料库或练习页时检查活动身份与会话版本，过期结果不能替新题判分。
- 跨两个数据库没有全局事务。正式评级先预留唯一事件，再提交一次，最后用原生凭证确认。退出时若结果有歧义，保留待核查，禁止重放。撤销及同步后重新核对真实记录。
- 知识同步先重新计算差异，批量提交，再核对保存的字段和 GUID。若写入后在映射落盘前退出，重新索引已有知识 ID，恢复映射或转入核查。
- 远端写入前检查回传开关、当前事件和版本，先持久化待核验状态。丢失响应时先查远端事件标记。诊断页可查看积存证据，网络故障不阻止本地判分。
- 设备间使用原有 Anki 同步。独立训练库及日报不在媒体目录中。没有启动常驻服务、修改系统音量、增设外部监听或在手机部署插件。
