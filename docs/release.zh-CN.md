# 0.1.0 发行说明

[English](release.md) | 简体中文

## 运行环境

- Linux。
- Python 3.11+，包含 `curses`，无需第三方 Python 依赖。
- herdr 0.9.0 或以上，以及在其中运行的 Codex CLI。

## 版本功能

- 按对话轮次展示 Codex 文件修改产生的代码差异，不依赖 Git，不记录 shell 或其他程序产生的变更。
- 自动识别当前 Codex 会话，以悬浮窗打开，持续跟随新内容。
- 首次加载最近 100 轮，向上翻页时每次补充 50 轮，不统计完整会话总轮数。
- 有代码修改时，用户问题显示在文件与代码差异两栏共同的上方；无代码修改时显示问题及 AI 最终回答。
- 支持自动换行、外部编辑器配置和会话定位诊断。

安装、Session ID 配置及日常使用见 [README](../README.zh-CN.md)。

## 构建和使用

在源码根目录运行：

```sh
python3 scripts/build_release.py
```

生成以下文件：

- `dist/herdr-turn-review-0.1.0.tar.gz`
- `dist/herdr-turn-review-0.1.0.tar.gz.sha256`

发行包包含 MIT 许可证、插件清单、启动入口、源码、文档、合成示例和测试；不包含开发日志、运行诊断、本机真实会话或个人配置。

将压缩包和校验文件放在同一目录，在该目录中校验并解压：

```sh
sha256sum -c herdr-turn-review-0.1.0.tar.gz.sha256
tar -xzf herdr-turn-review-0.1.0.tar.gz
cd herdr-turn-review-0.1.0
```

在 herdr 管理的普通终端中注册解压目录：

```sh
./bin/herdr-turn-review --doctor
./bin/herdr-turn-review --install
```

确认检查与注册成功后，按 [README](../README.zh-CN.md#3-配置-session-id-显示) 配置 Session ID 显示，聚焦 Codex 终端并执行插件动作 **Codex Turn Review: Current Session Diff**。按 `q` 关闭悬浮窗。

注册后需保留解压目录；移动目录或更新插件后，在对应目录重新执行 `--install`。

## 发布前检查

在源码根目录运行测试：

```sh
python3 -m unittest discover -s tests -q
```

测试通过后构建发行包，将 `.tar.gz` 和 `.sha256` 一同上传至对应版本的 GitHub Release。
