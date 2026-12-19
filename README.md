# Deutsch Studio · 德语冲刺

面向 Anki Desktop 的德语 A2/B1 复习插件。支持按词性配色、名词合填、动词固定搭配和变位、错栏抽考、每日累计学习用时，以及可选的 Notion 同步与 AI 输出练习。

## 下载和开发

[下载最新正式版插件](https://github.com/Super-Zane/Anki-Deutsch/releases/latest/download/Deutsch-Studio.ankiaddon) · [版本说明](https://github.com/Super-Zane/Anki-Deutsch/releases/latest) · [历史版本](https://github.com/Super-Zane/Anki-Deutsch/releases)

在 Anki 桌面版选择 **工具 → 插件 → 从文件安装**，选中下载的 `.ankiaddon`，安装后重启。A2/B1 完整回忆依赖对应笔记类型的字段，可参考 [字段对照](docs/FIELDS.md) 和 [模板](templates)。

源码以 `main` 分支为准。GitHub Actions 在推送到 `main` 或提交拉取请求时运行测试并构建插件。发布时，从对应提交的成功构建中下载并解压 `deutsch-studio-ankiaddon`，核对插件版本与标签一致，再将 `Deutsch-Studio.ankiaddon` 原名附到 GitHub Release。保留这个文件名，页首的下载链接就会指向最新正式版。

使用 Python 3.13 构建本地安装包。

```sh
python3 scripts/build.py
python3 -m pip install 'PyQt6>=6.9,<7'
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests
```

桌面实测使用 Anki Desktop 26.11，语音和凭据存储依赖 macOS。Windows 和 Linux 的完整桌面流程尚待验证。

## 模板和数据

`templates/A2` 与 `templates/B1` 各有正面、背面与样式。覆盖模板前先导出现有笔记类型。插件安装包、模板与笔记内容是独立的。完整的个人词库、学习历史、第三方教材和音视频文件不随仓库分发。内置词频数据是两套公开样题的词形汇总，不能用作真实考频。

## 可选同步和 AI

在自己的 Notion 工作区创建结构匹配的数据源，并通过 `DEUTSCH_STUDIO_CARDS_SOURCE`、`DEUTSCH_STUDIO_ARCHIVE_SOURCE` 和 `DEUTSCH_STUDIO_GERMAN_BACKEND` 向 Anki 进程传入两个数据源 ID 和德语后台页面 ID。也可在插件所在目录的上一级创建 `.local/notion-sources.json`，用 `CARDS_SOURCE`、`ARCHIVE_SOURCE`、`GERMAN_BACKEND` 和可选的 `EXCLUDED_PAGES` 配置。数据源字段以 `deutsch_studio/notion.py` 中的校验定义为准。

在插件设置中保存自己的 Notion 或 AI 凭据。每日复盘脚本面向本机 Anki 数据和已配置的 Notion 工作区。GitHub Actions 只运行测试和构建。

[架构](docs/ARCHITECTURE.md) · [算法](docs/ALGORITHM.md) · [AI 接口](docs/PROVIDER.md)

`examples/A2.tsv` 和 `examples/B1.tsv` 提供原创例句演示卡。可导入自建的四字段笔记类型，列顺序为德语、中文、词形和搭配、例句。
