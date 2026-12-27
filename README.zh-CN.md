<div align="center">

# pi-build-ui

**借鉴 Grok Build 交互设计的 [pi](https://pi.dev) 终端界面：紧凑、键盘优先。**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[English](README.md) · 中文

</div>

<!-- TODO：放一段 GIF：Alt+O 逐块浏览输出、打开 diff、把一行引用进草稿 -->

pi-build-ui 借鉴 [Grok Build TUI](https://github.com/xai-org/grok-build) 的交互思路：紧凑的输入框、一个快捷操作菜单、低饱和面板、可以逐块浏览的输出。它是独立的 pi 扩展，和 xAI 没有关系；pi 原有的能力全部保留：滚动、鼠标选择、输入历史、中文输入法、粘贴、`/` 和 `@` 补全、取消和原生状态栏。

## 安装

```bash
pi install git:github.com/zzhan111/pi-build-ui
```

然后 `/reload`，在 `/settings` 里选 `build` 主题（另带一个 `build-purple`）。

## 按键

| 按键 | 作用 |
|---|---|
| `Alt+K` 或 `/ui` | 快捷操作菜单（命令只填进输入框，按 Enter 才执行） |
| `Alt+O` | 浏览输出：逐块选择消息、工具结果、thinking 和 shell 输出 |
| `↑` `↓` / `PgUp` `PgDn` / `Home` `End` | 在块之间移动 |
| `←` `→` | 折叠或展开工具结果、文件编辑、shell 输出、thinking |
| `[` / `]` | 全部折叠 / 全部展开 |
| `Shift+←` `Shift+→` | 跳到上一条 / 下一条用户消息 |
| `Enter` | 看全文，`edit` 看保存的 diff |
| `y` | 复制整块 |
| `p` | 把整块（或选中的行）追加到草稿 |
| `:` | 搜索块（阅读器里搜当前块） |
| `V` | 阅读器里多行选择 |
| `o` | 块被截断时从磁盘载入全文 |
| `Esc` | 逐级返回：阅读器 → 块选择 → 输入框 |

双击消息直接打开阅读器。一轮生成结束、输入框为空时自动进入块选择；打字就回到输入框。

`Alt+K` 和 `Alt+O` 可以在 `~/.pi/agent/build-ui.json` 里改（首次加载时自动生成带注释的文件），改完 `/reload`。

## 兼容性

在 pi 1.5.0 上测试。浏览输出时会临时装饰 pi 自己的布局、退出时还原，所以 pi 升级改了内部布局时，这里可能要跟着更新。

## 搭配

- [pi-session-dashboard](https://github.com/zzhan111/pi-session-dashboard)：`Alt+K` 菜单里有 `/dashboard` 入口。

## 开发

```bash
npm test                       # 单元测试
python3 test/check-build-ui.py # 用真实 pi + tmux 检查，不调用模型
```

完整说明见 [docs/build-ui.zh-CN.md](docs/build-ui.zh-CN.md)。

## 许可证

MIT
