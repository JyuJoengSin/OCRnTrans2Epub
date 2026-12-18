# OCRnTrans2Epub — 项目上下文（给后续会话 / agent 的交接说明）

## 这是什么
macOS 原生工具：PDF →（文本抽取或 Apple Vision OCR）→ DeepSeek API 翻译非中文段落 → 段落交替的双语 EPUB3（原文段 + 译文段）。
仓库：https://github.com/JyuJoengSin/OCRnTrans2Epub ｜ 当前版本 v0.1.0（已发布 GitHub Release，自包含 .app，Apple Silicon + macOS 14+）。

## 用户已拍板的决定（不要轻易改）
- 翻译走 DeepSeek API，默认模型 `deepseek-chat`（服务端别名 → `deepseek-flash`）。不要建议换成 `deepseek-v4-pro`：默认 thinking 会输出空 content 且慢很多。
- 混合型 PDF 自动探测（文本型直接抽取 / 扫描型走 OCR / 乱码文本层判为扫描）。
- 双语排版：段落级原文与译文交替；字号统一（`.src`/`.tgt` 与标题同级）。
- 架构：固定流水线 + 可调参数，不做节点画布。
- 尽可能复用开源轮子：pypdfium2（PDF 解析/渲染）、Pillow（图像→EPUB 时转码）、Apple Vision（OCR，Swift 工具）。
- 自用优先，MIT 许可，作者 GitHub `JyuJoengSin` / 邮箱 `slou_haa@outlook.com`。

## 目录与关键文件
- `ocrntrans2epub/` Python 引擎
  - `__main__.py` CLI（`python -m ocrntrans2epub <pdf>`）
  - `pipeline.py` 流水线编排 + 阶段缓存，`STAGE_SCHEMA` 修改布局逻辑时递增
  - `probe.py` 页面类型探测；`extract.py` 文本型抽取；`ocr.py` Vision OCR + 异常行重识别
  - `layout.py` OCR 行框 → 分栏/段落/标题；`outline.py` 书签 + 页眉 → 章节树
  - `plates.py` 整页图版（封面、地图）检测渲染
  - `translate.py` 翻译、缓存、用量；`costs.py` 定价/高峰/预估；`config.py` API 配置
  - `epub.py` EPUB3 生成；`cache.py` 路径与阶段缓存（支持 `OCRNTRANS2EPUB_CACHE`）
- `tools/` Swift Vision OCR 工具源码（`ocr.swift` → `ocrntrans2epub-ocr`，`line_ocr.swift` → `ocrntrans2epub-line-ocr`），编译目标 `arm64-apple-macosx14.0`
- `app/` SwiftUI 外壳（SwiftPM，`Package.swift` 平台 macOS 14）
  - `Sources/OCRnTrans2EpubApp/{OCRnTrans2EpubApp,ContentView,Engine,SettingsView}.swift`
  - `build_app.sh` 开发用打包；`build_release.sh` 自包含发布打包（内嵌 CPython 3.13.5 + pypdfium2 + PIL + OCR 工具，生成 `dist/OCRnTrans2Epub-<ver>-macos-arm64.zip`）
- `README.md` 面向用户；`LICENSE` MIT
- 运行期数据（已 .gitignore）：`cache/`、`input/`、`output/`、`.venv/`、`app/.build/`、`app/dist/`

## 常用命令（在项目根目录执行）
```bash
# 开发 CLI（使用项目 .venv）
.venv/bin/python -m ocrntrans2epub input/book.pdf                 # 全流程
.venv/bin/python -m ocrntrans2epub input/book.pdf --estimate      # 只预估翻译费用
.venv/bin/python -m ocrntrans2epub input/book.pdf --pages 0-2,10 --no-translate
# 开发用 App
cd app && ./build_app.sh && open dist/OCRnTrans2Epub.app
# 发布版：打 zip（当前版本号来自 Info.plist，也可传参）
cd app && ./build_release.sh
# 发布到 GitHub（gh 已登录、HTTPS 协议）
git add -A && git commit -m "..." && git push
git tag -a vX.Y.Z -m "..." && git push origin vX.Y.Z
gh release create vX.Y.Z app/dist/OCRnTrans2Epub-X.Y.Z-macos-arm64.zip --title ... --notes ...
```

## 环境与配置
- 开发环境：macOS（Apple Silicon）、`uv` 管理的 Python 3.13 虚拟环境 `.venv`（仅 `pypdfium2`、`pillow`）、Xcode 命令行工具（`swiftc`）。
- API Key 优先级：`--api-key` > `DEEPSEEK_API_KEY` 环境变量 > `~/Library/Application Support/OCRnTrans2Epub/config.json`（App 的“API 设置”写入，0600）> 本机 `codewhale` 已配置的 deepseek 凭据。
- 环境变量：`OCRNTRANS2EPUB_ROOT`（引擎根目录）、`OCRNTRANS2EPUB_CONFIG`（配置路径）、`OCRNTRANS2EPUB_CACHE`（缓存目录）。
- 缓存：阶段产物在 `cache/work/<文件名-hash>/`；翻译缓存全局 `cache/translations.json`（按模型+提示词+原文哈希；并发写入用锁+唯一临时文件+os.replace）。缓存键含文件绝对路径与 mtime，移动/改名 PDF 会重新 OCR，改输出可以改回。
- 发布版 App 的缓存：`~/Library/Application Support/OCRnTrans2Epub/cache/`；默认输出：`~/Documents/OCRnTrans2Epub/output/`。

## 测试样本与已验证结果
- `input/人妻约会指南.pdf`（文本型，97 页，保留 18 张内嵌插图、12 图注、64 脚注）→ `output/rq_full.epub`。
- `input/vdoc.pub_ulysses-annotated-notes-for-james-joyces-ulysses-.pdf`（扫描版 695 页；OCR 缓存约 2:40；修复 375 异常行；25 章、37 图版页、8949 对双语、7.3MB）→ `output/vdoc.pub_ulysses-annotated-notes-for-james-joyces-ulysses-.bilingual.epub`。
- `input/红丸觉醒第三版 - Chris李.pdf`：乱码文本层，自动判扫描走 OCR。
- 费用实测：整本 Ulysses 预估 $0.68（off-peak $0.53–0.83），单页实测约 $0.0009。
- 发布包验证：解压到 `tmp` 后 `codesign --verify --deep --strict` 通过；在内嵌 Python 下文本型与扫描型样本均可跑通，缓存写入用户目录而非 bundle。

## 已知限制 / 待办
- **未做 Apple 公证**：ad-hoc 签名；其他 Mac 首次打开需在“系统设置 → 隐私与安全性 → 仍要打开”，或 `xattr -dr com.apple.quarantine /Applications/OCRnTrans2Epub.app`。
- 仅 Apple Silicon（arm64）；未做 Universal Binary / Intel。
- `deepseek-v4-pro` 默认 thinking 不可用（见上）；如要用思考模式需在请求里显式关闭。
- 复杂版面（表格、竖排、公式）OCR 仍需人工校对；无页眉的扫描书分章依赖书签。
- 翻译逐段请求，长书慢；可调并发（`--concurrency`），支持断点续跑。
- 目标语言固定简体中文。

## 工作方式约定
- 修改布局/分块逻辑后记得递增 `pipeline.py` 的 `STAGE_SCHEMA`，旧缓存才会失效。
- 改完代码至少跑：`python -m py_compile ocrntrans2epub/*.py`、一次 CLI 冒烟（可 `--pages` + `--no-translate`）、`cd app && ./build_app.sh`（Swift 有改动时）；发布改动再跑 `build_release.sh` 并按需发 Release。
- Git 操作走 HTTPS（`gh` 已登录账号 `JyuJoengSin`）。
