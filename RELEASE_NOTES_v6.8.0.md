# 剪贴板记录器 v6.8.0

面向 Windows 的本地优先剪贴板历史管理工具。本版本专注于**极致轻量化瘦身与低待机内存占用**，在零功能阉割、不引入 UPX 误报风险的前提下，将单文件体积缩减 45% 并大幅压低托盘待机内存。

## 主要优化

- **单文件体积减半（17.08 MB → 9.39 MB，-45.0%）**：新增精简打包配置 `packaging/ClipboardLogger.spec`，剔除未使用的 `setuptools`、网络/异步标准库、OpenSSL（SHA-256 走 Python 3.13 内置 `_sha2`）、Pillow 未用编解码器与 Tcl 冗余时区/语言数据；
- **修复 64 位工作集内存回收**：为 `GetCurrentProcess` / `EmptyWorkingSet` / `SetProcessWorkingSetSize` 补齐 64 位 `HANDLE` 参数声明，使托盘待机内存回收真正生效；
- **托盘待机卸载列表节点**：窗口隐藏到托盘 10 秒后自动卸载 Treeview 的 Tcl 行节点与缩略图缓存，隐藏期间新复制记录不再触发无效 UI 重绘，重新打开窗口时无缝还原选中项与滚动位置（2,900 条模拟记录实测托盘待机工作集可降至主进程约 3.3 MB、含引导进程合计约 12.1 MB）；
- **启动去重消除全量字典拷贝**：后台自检仅按需复制待补齐哈希的记录；
- **自动化验证**：72 项自动化测试全部通过。

## 下载

下载 `ClipboardLogger-6.8.0-win64.exe` 后直接运行，无需安装 Python。

首次运行时，Windows 可能显示来自未知发布者的安全提示。本项目当前未购买代码签名证书；请核对同一 Release 页面提供的 SHA-256 后再运行。

## 隐私

剪贴板历史、图片、分类、设置和错误日志只保存在程序所在目录，不会上传。请勿将包含个人剪贴板数据的运行目录整体分享给他人。

## 校验

Release 同时提供 `SHA256SUMS.txt`。可在 PowerShell 中执行：

```powershell
Get-FileHash .\ClipboardLogger-6.8.0-win64.exe -Algorithm SHA256
```

输出值应与 `SHA256SUMS.txt` 完全一致。
