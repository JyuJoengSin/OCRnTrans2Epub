import Foundation
import AppKit

struct RunConfig {
    var pdfURL: URL
    var pages: String
    var title: String
    var outURL: URL?
    var translate: Bool
    var force: Bool
    var workers: Int
    var concurrency: Int
    var langs: String
    var engineRoot: URL
    var estimate: Bool = false
}

/// Locates the Python engine inside a development checkout or a self-contained app bundle.
enum EngineLayout {
    static func pythonURL(in root: URL) -> URL? {
        let fm = FileManager.default
        let venv = root.appendingPathComponent(".venv/bin/python")
        if fm.isExecutableFile(atPath: venv.path) { return venv }
        let embedded = root.appendingPathComponent("python/bin/python3.13")
        if fm.isExecutableFile(atPath: embedded.path) { return embedded }
        return nil
    }

    static func isEngineRoot(_ u: URL) -> Bool {
        pythonURL(in: u) != nil
    }

    static func isEmbedded(_ root: URL) -> Bool {
        FileManager.default.isExecutableFile(atPath: root.appendingPathComponent("python/bin/python3.13").path)
    }
}

@MainActor
final class Engine: ObservableObject {
    @Published var logLines: [String] = []
    @Published var isRunning = false
    @Published var status: String = "就绪"
    @Published var outputURL: URL? = nil
    @Published var exitCode: Int32? = nil
    @Published var estimateSummary: String? = nil
    @Published var usageSummary: String? = nil
    @Published var costUSD: Double? = nil

    private var isEstimateRun = false

    private var process: Process?
    private var outBuf = ""
    private var errBuf = ""
    private let maxLines = 4000

    func run(_ cfg: RunConfig) {
        guard !isRunning else { return }
        outputURL = nil
        exitCode = nil
        estimateSummary = nil
        usageSummary = nil
        costUSD = nil
        isEstimateRun = cfg.estimate
        let root = cfg.engineRoot
        guard let python = EngineLayout.pythonURL(in: root) else {
            logLines.append("错误: 找不到 Python 引擎 \(root.path)")
            status = "引擎缺失"
            return
        }
        logLines.removeAll()
        logLines.append("$ \(python.path) -m ocrntrans2epub \(cfg.pdfURL.path)")

        var args = ["-m", "ocrntrans2epub", cfg.pdfURL.path]
        let pages = cfg.pages.trimmingCharacters(in: .whitespacesAndNewlines)
        if !pages.isEmpty { args += ["--pages", pages] }
        let title = cfg.title.trimmingCharacters(in: .whitespacesAndNewlines)
        if !title.isEmpty { args += ["--title", title] }
        if !cfg.estimate, let out = cfg.outURL ?? defaultOutputURL(cfg: cfg, root: root) {
            args += ["--out", out.path]
        } else if let out = cfg.outURL {
            args += ["--out", out.path]
        }
        if !cfg.translate { args += ["--no-translate"] }
        if cfg.force { args += ["--force"] }
        if cfg.estimate { args += ["--estimate"] }
        args += ["--workers", String(cfg.workers), "--concurrency", String(cfg.concurrency), "--langs", cfg.langs]
        logLines.append("$ " + args.map { $0.contains(" ") ? "\"\($0)\"" : $0 }.joined(separator: " "))

        let p = Process()
        p.executableURL = python
        p.arguments = args
        p.currentDirectoryURL = root
        var env = ProcessInfo.processInfo.environment
        let extra = "/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:\(NSHomeDirectory())/.local/bin"
        env["PATH"] = extra + ":" + (env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin")
        env["PYTHONUNBUFFERED"] = "1"
        if env["LANG"] == nil { env["LANG"] = "en_US.UTF-8" }
        if EngineLayout.isEmbedded(root) {
            env["PYTHONPATH"] = root.path
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            env["OCRNTRANS2EPUB_CACHE"] = appSupport.appendingPathComponent("OCRnTrans2Epub/cache").path
        }
        p.environment = env

        let outPipe = Pipe()
        let errPipe = Pipe()
        p.standardOutput = outPipe
        p.standardError = errPipe
        outBuf = ""
        errBuf = ""

        outPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty {
                h.readabilityHandler = nil
                return
            }
            guard let s = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor [weak self] in self?.consume(s, isErr: false) }
        }
        errPipe.fileHandleForReading.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty {
                h.readabilityHandler = nil
                return
            }
            guard let s = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor [weak self] in self?.consume(s, isErr: true) }
        }

        p.terminationHandler = { [weak self] proc in
            Task { @MainActor [weak self] in
                guard let self else { return }
                outPipe.fileHandleForReading.readabilityHandler = nil
                errPipe.fileHandleForReading.readabilityHandler = nil
                self.exitCode = proc.terminationStatus
                self.isRunning = false
                if self.isEstimateRun {
                    self.status = proc.terminationStatus == 0 ? "预估完成" : "预估失败（退出码 \(proc.terminationStatus)）"
                } else if proc.terminationStatus == 0 {
                    if let u = self.outputURL {
                        self.status = "完成: \(u.lastPathComponent)"
                    } else {
                        self.status = "完成"
                    }
                } else if proc.terminationStatus == 15 {
                    self.status = "已停止"
                } else {
                    self.status = "失败（退出码 \(proc.terminationStatus)）"
                }
                self.isEstimateRun = false
                self.process = nil
            }
        }

        self.process = p
        do {
            try p.run()
            isRunning = true
            status = "启动中…"
        } catch {
            logLines.append("启动失败: \(error.localizedDescription)")
            status = "启动失败"
        }
    }

    func stop() {
        process?.terminate()
        status = "正在停止…"
    }

    /// Self-contained app builds default to ~/Documents/OCRnTrans2Epub/output.
    private func defaultOutputURL(cfg: RunConfig, root: URL) -> URL? {
        guard EngineLayout.isEmbedded(root) else { return nil }
        let docs = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
        let dir = docs.appendingPathComponent("OCRnTrans2Epub/output")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let title = cfg.title.trimmingCharacters(in: .whitespacesAndNewlines)
        let stem = title.isEmpty ? cfg.pdfURL.deletingPathExtension().lastPathComponent : title
        return dir.appendingPathComponent(stem + ".bilingual.epub")
    }

    private func consume(_ s: String, isErr: Bool) {
        if isErr { errBuf += s } else { outBuf += s }

        func drain(_ buf: inout String, fromErr: Bool) {
            while let idx = buf.firstIndex(of: "\n") {
                var line = String(buf[..<idx])
                buf = String(buf[buf.index(after: idx)...])
                if line.hasSuffix("\r") { line.removeLast() }
                if line.isEmpty { continue }
                self.addLine(line)
            }
        }
        if isErr { drain(&errBuf, fromErr: true) } else { drain(&outBuf, fromErr: false) }
    }

    private func parseEstimate(_ line: String) {
        func value(_ key: String) -> String? {
            for part in line.split(separator: " ") {
                let p = String(part)
                if p.hasPrefix(key + "=") { return String(p.dropFirst(key.count + 1)) }
            }
            return nil
        }
        let blocks = value("blocks") ?? "?"
        let cached = value("cached") ?? "?"
        let toTranslate = value("to_translate") ?? "?"
        let inTok = value("in_tokens") ?? "?"
        let outTok = value("out_tokens") ?? "?"
        let cost = (value("cost_usd") ?? "").replacingOccurrences(of: "$", with: "")
        let range = value("range") ?? ""
        let peak = line.contains("off-peak") ? "非高峰" : "高峰"
        var s = "预估：共 \(blocks) 段（已缓存 \(cached)，待翻译 \(toTranslate)），输入约 \(inTok) tokens，输出约 \(outTok) tokens"
        if !cost.isEmpty { s += "，预估费用 $\(cost)" }
        if !range.isEmpty { s += "（区间 \(range)）" }
        s += " · \(peak)时段"
        estimateSummary = s
        if let c = Double(cost), c > 0 { costUSD = c }
    }

    private func parseUsage(_ line: String) {
        func value(_ key: String) -> String? {
            for part in line.split(separator: " ") {
                let p = String(part)
                if p.hasPrefix(key + "=") { return String(p.dropFirst(key.count + 1)) }
            }
            return nil
        }
        let req = value("requests") ?? "0"
        let prompt = value("prompt_tokens") ?? "0"
        let completion = value("completion_tokens") ?? "0"
        let hit = value("cache_hit_tokens") ?? "0"
        let miss = value("cache_miss_tokens") ?? "0"
        let cost = (value("cost_usd") ?? "").replacingOccurrences(of: "$", with: "")
        usageSummary = "实际用量：请求 \(req) 次，输入 \(prompt) tokens（缓存命中 \(hit)，未命中 \(miss)），输出 \(completion) tokens，费用 $\(cost)"
        if let c = Double(cost) { costUSD = c }
    }

    private func addLine(_ line: String) {
        logLines.append(line)
        if logLines.count > maxLines {
            logLines.removeFirst(logLines.count - maxLines)
        }
        if line.hasPrefix("probe:") {
            status = "探测 PDF 文本层…"
        } else if line.hasPrefix("ocr:") {
            status = "OCR 识别中…"
        } else if line.hasPrefix("translated ") {
            status = "翻译中 " + line.replacingOccurrences(of: "translated ", with: "")
        } else if line.hasPrefix("translate:") {
            status = "翻译中…"
        } else if line.hasPrefix("estimate:") {
            self.parseEstimate(line)
            status = "费用预估完成"
        } else if line.hasPrefix("usage:") {
            self.parseUsage(line)
        } else if line.hasPrefix("outline:") {
            status = "生成章节结构…"
        } else if line.hasPrefix("done:") {
            status = "生成 EPUB…"
        } else if line.hasPrefix("validated:") {
            let path = line.replacingOccurrences(of: "validated:", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if !path.isEmpty {
                self.outputURL = URL(fileURLWithPath: path)
            }
        }
    }
}
