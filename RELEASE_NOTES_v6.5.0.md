# 剪贴板记录器 v6.5.0

面向 Windows 的本地优先剪贴板历史管理工具。本版本集中完善数据安全、界面体验、可靠性和开源发布质量。

## 主要亮点

- 文本与图片剪贴板历史、搜索、分类、置顶、预览和导出；
- 亮色与暗色主题，Windows Per-Monitor V2 高 DPI 支持；
- 原子持久化、损坏数据提示、安全图片路径和滚动错误日志；
- FIFO 图片处理、过期后台任务隔离和有超时保护的安全退出；
- 首次使用及托盘提示、列表排序、键盘快捷键和脱敏隐私说明；
- 54 项自动化测试以及 Windows GitHub Actions 持续集成。

## 下载

下载 `ClipboardLogger-6.5.0-win64.exe` 后直接运行，无需安装 Python。

首次运行时，Windows 可能显示来自未知发布者的安全提示。本项目当前未购买代码签名证书；请核对同一 Release 页面提供的 SHA-256 后再运行。

## 隐私

剪贴板历史、图片、分类、设置和错误日志只保存在程序所在目录，不会上传。请勿将包含个人剪贴板数据的运行目录整体分享给他人。

## 校验

Release 同时提供 `SHA256SUMS.txt`。可在 PowerShell 中执行：

```powershell
Get-FileHash .\ClipboardLogger-6.5.0-win64.exe -Algorithm SHA256
```

输出值应与 `SHA256SUMS.txt` 完全一致。
