<div align="center">

![](assets/icon.svg)

# Aftermath

**看清 Claude Code 在代码仓库之外改动了你电脑上的哪些东西，并能撤销。**

[English](README.md) | 简体中文

![Claude 搭建一个项目，Aftermath 列出仓库之外的六处改动，展示撤销的每一步，然后全部还原](assets/demo.gif)

</div>

Git 会告诉你 Claude 改了仓库里的什么，却不会告诉你其余的：为了让构建通过而装的全局包、Postgres 容器、还占着 5173 端口的开发服务器、写进 `~/.zshrc` 的那一行。Aftermath 会在这些改动发生时记下来，并且每一项都可以单独撤销。

## 安装

在 Claude Code 中输入：

```
/plugin install aftermath --marketplace JOSHI53/Aftermath
```

然后照常工作。如果某一轮改动了仓库之外的东西，你会看到一行提示。

| | |
|---|---|
| `/aftermath` | 这次会话的全部改动，每一项都能撤销 |
| `/aftermath:undo postgres` | 按名称或端口撤销，也可以写 `last`（最近一项）或 `all`（全部） |
| `/aftermath:scan` | 找出以前的会话留下的东西，安装本插件之前的也算 |
| `/aftermath:receipt` | 同样的内容，做成一张可以分享的小票 |

需要 Python 3.8 或更高版本，没有其他依赖。支持 macOS 和 Linux，暂不支持 Windows。安装一次，同一台电脑上的终端、桌面应用和 VS Code 都能用。

<details>
<summary>在 Claude 桌面应用中安装</summary>

<br>

桌面应用没有 `/plugin` 命令。请在 Code 标签页新建一个会话，运行位置选 **Local**，不要选 **Cloud**，然后粘贴下面这段话：

```
请用你自己的 Claude Code 程序安装一个插件。先运行 "$CLAUDE_CODE_EXECPATH" plugin marketplace add JOSHI53/Aftermath，再运行 "$CLAUDE_CODE_EXECPATH" plugin install aftermath@aftermath
```

之后新开的本地会话就会启用 Aftermath。

</details>

<details>
<summary>在 VS Code 中安装</summary>

<br>

1. 在 Claude Code 面板中输入 `/plugins`。
2. 在 **Marketplaces** 标签页添加 `JOSHI53/Aftermath`。
3. 在 **Plugins** 标签页找到 `aftermath`，点击 **Install**，再选择 **Install for you**。
4. 新开一个会话。

</details>

<details>
<summary>在 GitHub Copilot 中安装</summary>

<br>

在终端中运行：

```
copilot plugin marketplace add JOSHI53/Aftermath
copilot plugin install aftermath@aftermath
```

`/aftermath:report`、`/aftermath:undo`、`/aftermath:scan` 和 `/aftermath:receipt` 的用法与在 Claude Code 中相同。带按钮的列表只有 Claude Code 才有，在这里请用 `/aftermath:report` 代替 `/aftermath`。

目前只在 Copilot 的命令行工具中测试过。VS Code 和 Copilot 应用的底层相同，但还没有人在其中试过。

</details>

## 先看看 Claude 已经留下了什么

Claude Code 会把会话保留 30 天。不用安装插件，就能查出其中哪些东西还留在你的电脑上：

```
uvx --from git+https://github.com/JOSHI53/Aftermath aftermath receipt
```

<div align="center">

![一张小票：13 次会话，345 条命令，5 个 Docker 镜像，16 个 apt 包，共 1.4 GB](assets/receipt.svg)

</div>

小票上只有数量和大小，没有任何包、文件或项目的名称，可以放心分享。想看具体名称，请运行 `aftermath scan`。这两个命令都只查看，不改动任何东西。

## 它能发现什么

- **软件包**：Homebrew、npm、pnpm、yarn、bun、Volta、pip、pipx、uv、cargo、go、gem、deno、composer、dotnet、apt、dnf、pacman、snap、flatpak
- **还在运行的程序**：遗留的开发服务器和其他进程，以及它们占用的端口
- **Docker**：容器、镜像、卷和网络
- **文件**：项目之外被修改、新建或删除的文件，包括各种 dotfile
- **其他**：定时任务、登录项、系统服务、Node、Python 和 Rust 版本、本地模型、编辑器扩展、MCP 服务器
- **已经发出去的**：推送、PR、发布的包、部署。这些谁也撤销不了，列出来只是让你知道

它比较每条命令执行前后的状态，而不是根据命令内容去猜，所以藏在 `./setup.sh` 里的安装也能发现。

## 撤销时可以放心

- **先看到每一步**，例如 `brew uninstall jq`。你同意之后才会执行，而且只执行你同意过的步骤。
- **原来就有的不动**，其他软件还需要的不动，你自己后来改的内容也不动。
- **不强制**。进程会正常停止，从不使用 `kill -9`。Claude 创建的文件会移到回收文件夹，而不是直接删除。

它防的是意外，不是沙盒，也不会拦截有害的命令。

## 隐私

所有数据都留在你的电脑上：没有遥测，不需要账号，程序本身不联网。记录保存在 `~/.local/state/aftermath`，只有你能读取，其中包括文件被修改之前的副本，所以如果某个 dotfile 里有令牌，副本里也会有。记录在 30 天后删除，也可以用 `aftermath purge` 立即清除。

更多说明见[英文 README](README.md)。如果 Claude 留下了什么而 Aftermath 没有发现，欢迎 [告诉我](https://github.com/JOSHI53/Aftermath/issues/new/choose)。
