# OCRnTrans2Epub

将 PDF 转换为双语对照 EPUB 的 macOS 工具：解析文本型 PDF 或对扫描版 PDF 做 OCR，用 DeepSeek API 翻译非中文段落，生成段落交替的 EPUB3（含目录、插图、封面与地图页）。

## 功能

- **PDF 读取**：文本型 PDF 直接抽取（段落重建、标题、脚注、图注、内嵌插图）；扫描版 PDF 使用 Apple Vision OCR，双栏分栏、页眉页脚剔除、跨页/跨栏段落合并、异常合并行（错字）自动重识别
- **章节结构**：优先使用 PDF 书签层级，结合 OCR 页眉识别章节名，生成嵌套目录
- **图版页**：扫描版中的封面、地图、插页渲染为图片并插回原位置
- **双语翻译**：段落级调用 DeepSeek API，段落交替排版（原文段 + 译文段），字号统一；段落级缓存支持断点续跑
- **费用**：翻译前预估 token 与费用，翻译后统计实际用量与花费
- **macOS 原生外壳**：SwiftUI 界面，支持选择/拖入 PDF、参数配置、实时日志、打开输出；可在“API 设置”中填写自己的 API Key / Base URL / 模型

## 目录结构

```
ocrntrans2epub/         Python 引擎
  __main__.py           命令行入口
  pipeline.py           流水线编排与阶段缓存
  probe.py              页面类型探测（文本型/扫描型/乱码文本层）
  extract.py            文本型 PDF 提取（段落/脚注/图注/插图）
  ocr.py                Vision OCR 调用与异常行重识别
  layout.py             OCR 行框 -> 分栏 -> 段落/标题重建
  outline.py            书签 + OCR 页眉 -> 章节树
  plates.py             整页图版检测与渲染
  translate.py          DeepSeek 翻译、缓存、用量统计
  costs.py              价格表、高峰判断、费用预估
  config.py             API 配置（默认在 ~/Library/Application Support/OCRnTrans2Epub/config.json）
  epub.py               EPUB3 生成
tools/                  Swift Vision 工具源码与原型脚本
  ocr.swift             -> ocrntrans2epub-ocr（全页 OCR，输出 JSONL）
  line_ocr.swift        -> ocrntrans2epub-line-ocr（区域高分辨率重识别）
app/                    SwiftUI 外壳（SwiftPM）
  build_app.sh          编译并打包 dist/OCRnTrans2Epub.app
cache/  input/  output/   运行期数据（已 .gitignore）
```

## 环境要求

- macOS 14+（Apple Silicon）
- **直接下载 App**：无需安装 Python，也不需要 Xcode；只需要自己的 DeepSeek API Key
- **从源码运行**：Python 3.13（通过 [uv](https://github.com/astral-sh/uv) 管理虚拟环境）、Xcode 命令行工具（`swiftc`）

## 下载使用（推荐）

到 [Releases](https://github.com/JyuJoengSin/OCRnTrans2Epub/releases) 下载 `OCRnTrans2Epub-<版本>-macos-arm64.zip`，解压后得到 `OCRnTrans2Epub.app`，拖进“应用程序”文件夹即可。

首次打开时系统可能提示“无法验证开发者”（未公证的自签名应用）。处理方法：在“系统设置 → 隐私与安全性”里点“仍要打开”，或在终端执行：

```bash
xattr -dr com.apple.quarantine /Applications/OCRnTrans2Epub.app
```

内置的缓存位于 `~/Library/Application Support/OCRnTrans2Epub/cache/`，默认输出到 `~/Documents/OCRnTrans2Epub/output/`。API 设置仍在 App 的“API 设置”中填写。

## 从源码构建

```bash
cd OCRnTrans2Epub

# 1) Python 虚拟环境与依赖
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python pypdfium2 pillow

# 2) 编译 Swift OCR 工具（首次运行 OCR 时也会自动编译）
swiftc -O -target arm64-apple-macosx14.0 tools/ocr.swift -o tools/ocrntrans2epub-ocr
swiftc -O -target arm64-apple-macosx14.0 tools/line_ocr.swift -o tools/ocrntrans2epub-line-ocr

# 3) 配置 API Key（任选其一）
#    a. 环境变量: export DEEPSEEK_API_KEY="sk-..."
#    b. 在 App 的“API 设置”中填写
#    c. 创建 ~/Library/Application Support/OCRnTrans2Epub/config.json:
#       { "api_key": "sk-...", "base_url": "https://api.deepseek.com", "model": "deepseek-chat" }
#    d. 回退使用本机 codewhale 已配置的 deepseek 凭据
```

## 使用

### 命令行

```bash
# 全本转换（自动翻译）
.venv/bin/python -m ocrntrans2epub input/book.pdf

# 指定页码、输出、标题
.venv/bin/python -m ocrntrans2epub input/book.pdf --pages 0-2,10 --out output/book.epub --title "Book"

# 只做解析与 OCR，不翻译
.venv/bin/python -m ocrntrans2epub input/book.pdf --no-translate

# 只预估翻译费用（不调用翻译）
.venv/bin/python -m ocrntrans2epub input/book.pdf --estimate

# 忽略缓存重跑
.venv/bin/python -m ocrntrans2epub input/book.pdf --force
```

常用参数：`--pages`（0 起始页码，如 `0-2,10,20-25`）、`--concurrency`（翻译并发，默认 4）、`--workers`（OCR 线程，默认 4）、`--langs`（OCR 语言，默认 `en-US,zh-Hans`）、`--api-key` / `--base-url` / `--model`。

### macOS App

```bash
cd app
./build_app.sh            # 开发用：打包 dist/OCRnTrans2Epub.app（依赖项目 .venv）
./build_release.sh        # 发布用：把 Python 运行时、依赖、OCR 工具打进 App，生成 zip
open dist/OCRnTrans2Epub.app
```

`build_release.sh` 生成自包含 App（约 19 MB 压缩包）和对应 zip。发布压缩包不包含 `cache/`、`input/`、`output/`，也不含任何 API Key。

引擎目录自动探测（`OCRNTRANS2EPUB_ROOT` 环境变量 > App 内 `Contents/Resources/engine` > 开发目录 > 当前目录）。

## 工作流程与缓存

探测 → 提取/OCR → 异常行修复 → 图版页检测 → 翻译 → 章节结构 → EPUB 生成。

- 阶段产物缓存于 `cache/work/<文件名-hash>/`（probe / extract / ocr / ocr_repaired / ocr_blocks / images）
- 翻译缓存全局共享于 `cache/translations.json`（按模型 + 提示词 + 原文哈希索引）
- 修改布局逻辑会递增 `pipeline.py` 中的 `STAGE_SCHEMA`，旧缓存自动失效
- 翻译失败重跑自动跳过已缓存段落

## 定价与费用

内置 DeepSeek 官方定价（`ocrntrans2epub/costs.py`，按高峰/非高峰与缓存命中分别计价）。官方调价后请更新 `PRICING_USD_PER_M`。

## 已知限制

- OCR 依赖 Apple Vision，仅在 macOS 可用；复杂版面（表格、竖排、公式）仍需人工校对
- 扫描版章节标题依赖运行页眉识别，无页眉的书可能分章不准确
- 翻译默认逐段请求，整本长书耗时较长（可调并发，支持断点续跑）
- 默认翻译语言为简体中文；目标语言固定写在流水线中

## 许可

MIT（见 `LICENSE`）
