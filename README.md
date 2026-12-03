# 七月译笺 · Qiyue Yijian

<img src="app/pdf2zh/skins/app-icon.png" width="128" alt="七月译笺图标">

**七月AI工具出品的 Windows AI 论文翻译工作台。**

基于 [PDFMathTranslate 1.9.11](https://github.com/Byaidu/PDFMathTranslate) 的非官方 Windows 桌面增强版，用于 PDF 论文翻译、预览与独立导出。

## 下载与使用

从 [最新 Release](https://github.com/jnwjannajw/qiyue-yijian/releases/latest) 下载 Windows 64 位便携 ZIP 包，完整解压后双击 `七月译笺.exe`。请保留旁边的运行库和资源文件。

运行条件：Windows 10/11 64 位、.NET Framework 4.6.2 或更高版本、[Microsoft Edge WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/)。便携包已包含 Python、字体和版面识别模型。如提示 Visual C++ 运行库缺失，可运行包内 `vc_redist.x64.exe`。

1. 添加本地 PDF 或 PDF 下载链接。
2. 选择翻译服务、语言和页码；使用 API 服务时填写自己的密钥和模型。
3. 建议先试译首页，确认服务与排版效果后再处理全文。
4. 在导出区提前分别设置译文版和双语版的存储文件夹。
5. 开始翻译，完成后切换原文、译文和双语预览，分别导出 PDF。

## 桌面功能

- 三套独立皮肤：Hello Kitty 阅读伙伴、航海书房、竹影书斋；均支持浅色 / 暗色。
- 术语表编辑、命名保存和 CSV/TXT 导入，内置两份公开词表。
- 任务历史、失败任务参数恢复、同名文档独立保存。
- PDF 文字层检测与扫描页提示（不执行 OCR）。
- 数据占用查看、过期临时文件清理及校验迁移。
- 原文、译文、双语三种预览；连续滚动、阅读位置记忆、缩放与放大预览。
- 页面图像渲染，改善部分预览组件的中文显示问题。
- 译文版、双语版分别导出，独立记忆存储位置，同名文件自动编号。
- 显示文件名、页数、大小和生成时间，可打开文件与所在文件夹。
- 页数与段落进度、状态同步、重复任务防护与主动停止。
- 网页请求连接等待 5 秒、读取等待 20 秒；兼容 API 单次请求超时 60 秒。
- 默认排版流程连续 90 秒没有段落完成时停止任务。
- 高级设置逐项说明及内置使用指南；并发数限定为 1–16。

翻译服务通常需要网络或另行配置的本地模型服务。便携包未提供 API 密钥、服务余额或本地大模型。

## 源码结构

```text
app/pdf2zh/         修改后的 Python 翻译引擎与界面
source/desktop/    Windows 桌面壳、启动与构建脚本
requirements.txt   翻译引擎依赖约束
requirements-runtime.txt  已验证运行环境的版本快照
LICENSE            AGPL-3.0
```

大型运行库、字体和模型通过 Release 分发，不提交到 Git 历史。

## 从源码重建桌面版

构建脚本使用便携包的运行环境，避免重新收集 Python 嵌入式运行库和模型。

1. 下载并解压匹配版本的 Release 便携包，作为构建工作目录。
2. 将本仓库的 `app/pdf2zh/` 覆盖到该目录中的同名位置。
3. 将本仓库的 `source/desktop/` 覆盖到该目录中的同名位置。
4. 在 Windows PowerShell 中运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\source\desktop\build.ps1 -Package
```

输出位于该目录的 `dist/`。脚本使用 Windows 自带的 .NET Framework C# 编译器；匹配的 WebView2 SDK 程序集随便携包提供。

`requirements-runtime.txt` 记录 Python 3.12.9 / Windows x64 下的依赖版本；完整桌面功能请使用上述运行环境构建。

## 项目标识

软件名称：七月译笺。工具签名：七月AI工具。原创星月猫耳阅读少女图标的 SVG、PNG、ICO 文件位于 `app/pdf2zh/skins/`。非官方角色风格皮肤与相关品牌无隶属关系。

## 数据与隐私

配置、缓存、内部 PDF、日志和浏览器数据存放在 程序旁的 `data` 文件夹，可在程序旁的 `data-directory.txt` 指定其他数据位置（更换前须关闭应用并迁移旧数据）。最终导出目录由两种 PDF 分别设置。

API 密钥保存在本机配置中。不要提交 `.env`、配置文件、数据库、论文或日志。向翻译服务提交 PDF 文本前，请确认文档适合由该服务处理。

## 许可与致谢

本项目沿用 **AGPL-3.0**。源自 [Byaidu/PDFMathTranslate](https://github.com/Byaidu/PDFMathTranslate)，并使用 [BabelDOC](https://github.com/funstory-ai/BabelDOC)、Gradio、PyMuPDF 和 Microsoft WebView2 等组件。上游作者和依赖各自的版权与许可声明予以保留；便携包内包含相应许可文件。

桌面增强部分包括窗口生命周期、主题、预览、独立导出、状态与超时处理等。此项目不是上游官方发行版。
