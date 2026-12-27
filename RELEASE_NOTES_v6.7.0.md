# 剪贴板记录器 v6.7.0

面向 Windows 的本地优先剪贴板历史管理工具。本版本新增系统托盘一键勾选的 **Windows 开机自启** 功能，实现开机静默后台运行与低功耗剪贴板监听。

## 主要亮点

- **托盘右键一键勾选开机自启**：右键右下角系统托盘图标（或主窗口“程序”菜单）即可勾选/取消“开机自启”，使用用户级注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`，无需管理员权限；
- **开机静默后台启动**：开机自启时通过 `--autostart` 参数直接隐藏至系统托盘并自动启动低功耗剪贴板监听，不弹窗打扰，且仍保持不自动读取启动前已有剪贴板内容；
- **完整继承 v6.6.0 全部优化**：零开销 `GetClipboardSequenceNumber()` 监听、托盘待机自动释放缩略图与工作集内存、现代 Slate 亮/暗双主题、顶部常驻搜索栏、图片缩放预览与关于窗口仓库入口；
- **自动化验证**：68 项自动化测试全部通过。

## 下载

下载 `ClipboardLogger-6.7.0-win64.exe` 后直接运行，无需安装 Python。

首次运行时，Windows 可能显示来自未知发布者的安全提示。本项目当前未购买代码签名证书；请核对同一 Release 页面提供的 SHA-256 后再运行。

## 隐私

剪贴板历史、图片、分类、设置和错误日志只保存在程序所在目录，不会上传。请勿将包含个人剪贴板数据的运行目录整体分享给他人。

## 校验

Release 同时提供 `SHA256SUMS.txt`。可在 PowerShell 中执行：

```powershell
Get-FileHash .\ClipboardLogger-6.7.0-win64.exe -Algorithm SHA256
```

输出值应与 `SHA256SUMS.txt` 完全一致。
