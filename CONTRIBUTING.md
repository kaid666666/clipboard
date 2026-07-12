# 参与贡献

感谢你愿意改进剪贴板记录器。提交改动前请先搜索现有 Issue，避免重复工作。

## 本地验证

```powershell
python -m venv venv
.\venv\Scripts\activate
pip install -r requirements.txt
python -m pytest -q
```

## 提交要求

- 一个提交只解决一个明确问题，说明复现方式和验证结果。
- GUI 变更请附截图或 GIF；不要在截图中展示真实剪贴板隐私数据。
- 新逻辑应补充不依赖真实剪贴板或系统托盘的自动化测试。
- 不要提交 `venv/`、运行日志、剪贴板历史、图片或打包产物。
- 提交即表示你同意按本项目的 MIT License 发布贡献。

安全问题请勿公开提交 Issue，处理方式见 [SECURITY.md](SECURITY.md)。
