# 操作系统学习记录

[王道计算机考研《操作系统》](https://www.bilibili.com/video/BV1YE411D7nH/) 共 86 个分 P，总片长 25 小时 2 分 13 秒。勾选学完的分 P，按视频片长累计学习时长。

本课进度保存在 `.study-data/state-BV1YE411D7nH.json`，首次同步勾选记录时会自动创建 GitHub 分支 `study-progress-BV1YE411D7nH`。原《计算机组成原理》的 `.study-data/state.json` 和 `study-progress` 分支保持不变。

## 在每台电脑上使用

1. 安装 Python 3.9 或更新版本和 Git。用同一个 GitHub 账号克隆此私有仓库，HTTPS 登录可使用 Git Credential Manager，也可以用已配置的 SSH。
2. 在克隆目录运行 `python server.py`，打开 [本地学习记录页](http://127.0.0.1:8000/)。使用网页时保持命令窗口开启。
3. 勾选或取消分 P 后，网页会先保存到本机，然后自动推送。换电脑后打开网页会拉取最新记录，也可以点击「立即同步」。

如果在新建的仓库中自行首次配置，请先把代码推送到私有仓库并将其设为 `origin`。也可以运行 `python server.py --init-progress` 提前创建本课的进度分支。

断网时可继续勾选，待同步记录保存在本机 `.study-data` 目录，连接恢复后会自动重试。同一分 P 在不同电脑上有冲突时，以最后成功写入 GitHub 的修改为准。
